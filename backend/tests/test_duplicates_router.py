import asyncio
import os
import zipfile
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from gallery_dedup import AUTHOR_BLOCK_LIMIT
from sqlalchemy import select, update
from test_dedup_decisions import CROSS, FAVORITES, TITLE, api, versions
from test_dedup_links import Book, Cloud, pages

from galleryvault.app.routers import duplicates
from galleryvault.app.routers.duplicates import (
    DuplicateResolveRequest,
    dismiss_duplicate,
    duplicate_thumb,
    list_duplicates,
    resolve_duplicate,
    restore_duplicate,
)
from galleryvault.db.models import (
    Gallery,
    GalleryFingerprint,
    GalleryMetadata,
    GalleryTag,
    Tag,
    TaskRun,
)
from galleryvault.db.repositories.dedup_links import DedupLinkRepository
from galleryvault.db.repositories.favorites import FavoritesRepository
from galleryvault.services.dedup import copies as dedup_copies
from galleryvault.services.dedup.worker import worker_state
from galleryvault.services.deletion import (
    DeleteLock,
    LocalDeleteBusy,
    LocalDeleteLockLost,
    local_delete_lock,
)

__all__ = ["api"]


@pytest.mark.asyncio
async def test_list_duplicates(monkeypatch):
    groups_data = [
        {
            "gid": 12345,
            "copies": [
                {
                    "path": "/lib/g1",
                    "title": "Title 1",
                    "title_jpn": "タイトル1",
                    "tags": [{"namespace": "artist", "name": "foo"}],
                }
            ],
        }
    ]

    class FakeSession:
        pass

    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_duplicates(self):
            return groups_data

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(duplicates, "get_session", fake_get_session)
    monkeypatch.setattr(duplicates, "GalleryRepository", FakeRepo)

    res = await list_duplicates()
    assert set(res.keys()) == {"groups", "count"}
    assert res["count"] == 1
    assert len(res["groups"]) == 1
    assert "display_title" in res["groups"][0]["copies"][0]


@pytest.mark.asyncio
async def test_resolve_duplicate_outside_roots(tmp_path):
    body = DuplicateResolveRequest(path=str(tmp_path / "outside"), delete_others=False)
    with patch("galleryvault.app.routers.duplicates._in_roots", return_value=False):
        with pytest.raises(HTTPException) as exc_info:
            await resolve_duplicate(12345, body)
        assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_resolve_duplicate_group_not_found(tmp_path, monkeypatch):
    body = DuplicateResolveRequest(path=str(tmp_path / "copy"), delete_others=False)

    class FakeRepo:
        def __init__(self, session):
            pass

        async def list_duplicates(self):
            return []

    async def fake_get_session():
        yield object()

    monkeypatch.setattr(duplicates, "get_session", fake_get_session)
    monkeypatch.setattr(duplicates, "GalleryRepository", FakeRepo)
    monkeypatch.setattr(duplicates, "_in_roots", lambda p: True)

    with pytest.raises(HTTPException) as exc_info:
        await resolve_duplicate(12345, body)
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_dismiss_and_restore_duplicate(monkeypatch):
    class FakeSession:
        def begin(self):
            class _Ctx:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    pass

            return _Ctx()

    class FakeRepo:
        def __init__(self, session):
            pass

        async def set_duplicate_status(self, gid, status):
            return gid == 12345

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(duplicates, "get_session", fake_get_session)
    monkeypatch.setattr(duplicates, "GalleryRepository", FakeRepo)

    res = await dismiss_duplicate(12345)
    assert res == {"status": "dismissed"}

    res2 = await restore_duplicate(12345)
    assert res2 == {"status": "open"}

    with pytest.raises(HTTPException) as exc_info:
        await dismiss_duplicate(99999)
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_duplicate_thumb_invalid_keys():
    for bad_key in ["", "../secret", "sub/dir", r"win\path", "/absolute", ".."]:
        with pytest.raises(HTTPException) as exc_info:
            await duplicate_thumb(bad_key)
        assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_duplicate_thumb_valid_cached(tmp_path, monkeypatch):
    from types import SimpleNamespace

    thumb_root = tmp_path / "thumbs"
    dup_dir = thumb_root / "dup" / "validkey123"
    dup_dir.mkdir(parents=True)
    img_file = dup_dir / "0.jpg"
    img_file.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 10)

    fake_service = SimpleNamespace(root=thumb_root)
    monkeypatch.setattr(duplicates, "_get_thumb_service", lambda: fake_service)

    resp = await duplicate_thumb("validkey123")
    assert resp.status_code == 200
    assert Path(resp.path) == img_file


@pytest.mark.asyncio
async def test_cross_gid_get_without_scan(monkeypatch):
    from types import SimpleNamespace

    from galleryvault.app.routers.duplicates import list_cross_gid_groups

    async def fake_list(session, kind, *, status=None, present=None):
        assert kind == "cross_gid"
        return []

    async def not_scanned(session, kind):
        return False

    monkeypatch.setattr(duplicates, "list_groups", fake_list)
    monkeypatch.setattr(duplicates, "kind_scanned", not_scanned)

    res = await list_cross_gid_groups(session=SimpleNamespace())
    assert res == {"ready": False, "count": 0, "groups": []}


@pytest.mark.asyncio
async def test_cross_gid_ready_from_scan_marker_without_groups(monkeypatch):
    """A clean scan stores a marker, so ``ready`` survives a zero-group result."""
    from types import SimpleNamespace

    from galleryvault.app.routers.duplicates import list_cross_gid_groups

    async def fake_list(session, kind, *, status=None, present=None):
        return []

    async def scanned(session, kind):
        return True

    monkeypatch.setattr(duplicates, "list_groups", fake_list)
    monkeypatch.setattr(duplicates, "kind_scanned", scanned)

    res = await list_cross_gid_groups(session=SimpleNamespace())
    assert res == {
        "ready": True,
        "count": 0,
        "groups": [],
        "engine": "title",
        "total_groups": 0,
        "page": 1,
        "page_size": None,
        "counts": None,
        "stale": False,
    }


@pytest.mark.asyncio
async def test_cross_gid_get_serializes_persisted_group(monkeypatch):
    from types import SimpleNamespace

    from galleryvault.app.routers.duplicates import list_cross_gid_groups

    items = [
        {
            "gallery_id": 101,
            "gid": 111,
            "title": "Work Title",
            "title_jpn": "作品タイトル",
            "storage_path": "/path/to/111-Work",
            "storage_type": "folder",
            "url": None,
            "favorited": False,
            "legacy_keys": ["alice|work_old"],
        },
        {
            "gallery_id": None,
            "gid": 222,
            "title": "Work Title [DL版]",
            "title_jpn": None,
            "storage_path": None,
            "storage_type": None,
            "url": "https://exhentai.org/g/222/token",
            "favorited": True,
            "legacy_keys": ["alice|work_old"],
        },
    ]
    from datetime import UTC, datetime

    row = SimpleNamespace(
        id=3,
        kind="cross_gid",
        group_key="alice|work",
        artist="alice",
        status="open",
        present=True,
        payload={"items": items},
        legacy_keys=["alice|work_old"],
        last_seen_at=datetime.now(UTC),
    )

    async def fake_list(session, kind, *, status=None, present=None):
        return [row]

    monkeypatch.setattr(duplicates, "list_groups", fake_list)

    res = await list_cross_gid_groups(session=SimpleNamespace())
    assert res["ready"] is True
    assert res["count"] == 1
    group = res["groups"][0]
    assert group["id"] == 3
    assert group["key"] == "alice|work"
    assert group["status"] == "open"
    assert "legacy_keys" not in group
    assert len(group["items"]) == 2

    # Local item
    local_it = group["items"][0]
    assert local_it["gallery_id"] == 101
    assert "display_title" in local_it
    assert local_it["favorited"] is False
    assert "legacy_keys" not in local_it

    # Cloud item
    cloud_it = group["items"][1]
    assert cloud_it["gallery_id"] is None
    assert cloud_it["url"] == "https://exhentai.org/g/222/token"
    assert cloud_it["favorited"] is True
    assert "display_title" in cloud_it
    assert "legacy_keys" not in cloud_it

    # Verify the persisted payload was not mutated
    assert "legacy_keys" in items[0]


@pytest.mark.asyncio
async def test_cross_gid_post_refresh(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from galleryvault.app.routers.duplicates import refresh_cross_gid_groups
    from galleryvault.app.state import app_state

    async def fake_scan(session_factory):
        return []

    scan_mock = AsyncMock(side_effect=fake_scan)
    monkeypatch.setattr(
        "galleryvault.services.duplicates.scan_library_cross_gid_groups",
        scan_mock,
    )
    from datetime import UTC, datetime

    row = SimpleNamespace(
        id=4,
        kind="cross_gid",
        group_key="bob|title",
        artist="bob",
        status="open",
        present=True,
        payload={
            "items": [
                {
                    "gallery_id": 201,
                    "gid": 333,
                    "title": "Bob Title",
                    "title_jpn": None,
                    "storage_path": "/data/333",
                    "storage_type": "cbz",
                    "url": None,
                    "favorited": True,
                }
            ]
        },
        last_seen_at=datetime.now(UTC),
    )

    async def fake_list(session, kind, *, status=None, present=None):
        return [row]

    monkeypatch.setattr(duplicates, "list_groups", fake_list)

    class MockSessionFactory:
        def __call__(self):
            class _Ctx:
                async def __aenter__(self):
                    return object()

                async def __aexit__(self, *args):
                    pass

            return _Ctx()

    monkeypatch.setattr(app_state, "session_factory", MockSessionFactory())

    res = await refresh_cross_gid_groups(session=object())

    assert res["ready"] is True
    assert res["count"] == 1
    assert res["groups"][0]["key"] == "bob|title"


def test_cross_gid_routes_are_limited_to_dismiss_and_restore():
    from galleryvault.app.routers.duplicates import router

    paths = [r.path for r in router.routes]
    cross_gid = [p for p in paths if p.startswith("/api/library/duplicates/cross-gid")]
    expected = {
        "/api/library/duplicates/cross-gid",
        "/api/library/duplicates/cross-gid/refresh",
        "/api/library/duplicates/cross-gid/{group_id}/dismiss",
        "/api/library/duplicates/cross-gid/{group_id}/restore",
    }
    assert set(cross_gid) == expected
    for p in cross_gid:
        assert "delete" not in p.lower()
        assert "ignore" not in p.lower()
        assert "remove" not in p.lower()
        assert "resolve" not in p.lower()


def _duplicates_client(monkeypatch, calls, *, groups=None):
    """Bare FastAPI app exposing only the duplicates router (HTTP-level tests)."""

    class FakeSession:
        pass

    class FakeRepo:
        def __init__(self, session):
            pass

        async def set_duplicate_status(self, gid, status):
            calls.append((gid, status))
            return gid == 12345

        async def list_duplicates(self):
            return list(groups or [])

    async def fake_get_session():
        yield FakeSession()

    monkeypatch.setattr(duplicates, "GalleryRepository", FakeRepo)
    mini = FastAPI()
    mini.include_router(duplicates.router)
    mini.dependency_overrides[duplicates.get_session] = fake_get_session
    return TestClient(mini)


def test_duplicate_status_route_open_and_dismissed(monkeypatch):
    calls: list[tuple[int, str]] = []
    with _duplicates_client(monkeypatch, calls) as client:
        resp = client.post("/api/scan/duplicates/12345/dismissed")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"status": "dismissed"}

        resp = client.post("/api/scan/duplicates/12345/open")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"status": "open"}

        # Legacy routes must keep working until B5 collapses them.
        resp = client.post("/api/scan/duplicates/12345/dismiss")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"status": "dismissed"}

        resp = client.post("/api/scan/duplicates/12345/restore")
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"status": "open"}

    assert calls == [
        (12345, "dismissed"),
        (12345, "open"),
        (12345, "dismissed"),
        (12345, "open"),
    ]


def test_duplicate_status_route_rejects_unknown(monkeypatch):
    calls: list[tuple[int, str]] = []
    monkeypatch.setattr(duplicates, "_in_roots", lambda path: True)
    with _duplicates_client(monkeypatch, calls) as client:
        resp = client.post("/api/scan/duplicates/12345/resolved")
        assert resp.status_code == 422, resp.text
        assert calls == []

        # /resolve must not be shadowed by the {gid}/{status} route.
        resp = client.post(
            "/api/scan/duplicates/12345/resolve",
            json={"path": "/lib/copy", "delete_others": False},
        )
        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"] == "duplicate group not found"


# -- content engine lists (spec §8.1, §8.3) -------------------------------------

REFRESH = f"{CROSS}/refresh"

#: One pair for each shape a group can take.
MIXED = (
    Book(10, pages("a", 12)),
    Book(11, pages("a", 12)),
    Book(20, (*pages("c", 19), "c-one")),
    Book(21, (*pages("c", 19), "c-two")),
    Book(30, pages("b", 8), authors=("kite",)),
    Book(31, pages("b", 30), authors=("kite",)),
    Book(40, title=TITLE),
    Book(41, title=f"{TITLE} [Digital]"),
    Book(50, pages("d", 10)),
    Book(51, pages("d", 10), look=pages("d-unseen", 10), exact=False),
)

LINK_FIELDS = {
    "gid_a",
    "gid_b",
    "tier",
    "kind",
    "redundant_gid",
    "inside_gid",
    "shared",
    "a_in_b",
    "b_in_a",
    "looks_matched",
    "coverage",
    "decision",
}


async def _mixed(api) -> None:
    await api.fill(books=MIXED, clouds=())
    await api.settle()
    async with api.factory() as session, session.begin():
        await session.execute(update(Gallery).values(page_count=12))
    api.use("content")


def _by_first_gid(body) -> dict[int, dict]:
    return {min(item["gid"] for item in group["items"]): group for group in body["groups"]}


async def test_content_groups_have_the_contract_shape(api) -> None:
    await _mixed(api)

    body = await api.get(CROSS)

    assert (body["engine"], body["page"], body["page_size"], body["stale"]) == (
        "content",
        1,
        None,
        False,
    )
    assert body["count"] == body["total_groups"] == 5
    assert body["counts"] == {"deletable": 2, "version": 1, "review": 2}
    # deletable, then version, then review with the stronger evidence first
    assert [group["tier"] for group in body["groups"]] == [
        "deletable",
        "deletable",
        "version",
        "review",
        "review",
    ]
    assert [group["kind"] for group in body["groups"][3:]] == ["size_match", "title"]

    groups = _by_first_gid(body)
    same = groups[10]
    assert (same["id"], same["status"], same["whole_gid"], same["part_gids"]) == (
        None,
        "open",
        None,
        [],
    )
    assert same["items"][0]["gid"] == same["keeper_gid"]
    assert same["redundant_gids"] == [item["gid"] for item in same["items"][1:]]
    assert [item["role"] for item in same["items"]] == ["keeper", "redundant"]
    assert set(same["links"][0]) == LINK_FIELDS
    assert same["links"][0]["decision"] is None
    item = same["items"][0]
    assert item["cover_url"] == f"/api/galleries/{item['gallery_id']}/thumb/0"
    assert item["cover_data"] is None
    assert item["display_title"] == f"Invented Volume Number {item['gid']}"
    assert "storage_path" not in item

    contained = groups[30]
    assert (contained["keeper_gid"], contained["redundant_gids"]) == (31, [30])
    assert [item["gid"] for item in contained["items"]] == [31, 30]

    version = groups[20]
    assert (version["keeper_gid"], version["redundant_gids"]) == (None, [])
    assert [item["role"] for item in version["items"]] == ["member", "member"]


async def test_content_items_carry_their_tags(api, monkeypatch) -> None:
    await api.fill(
        books=(
            Book(30, pages("b", 8), authors=("kite",), favorited=True),
            Book(31, pages("b", 30), authors=("kite",), favorited=True),
            Book(40, title=TITLE, favorited=True),
        ),
        clouds=(Cloud(900, f"{TITLE} [Chinese]"),),
    )
    await api.settle()
    async with api.factory() as session, session.begin():
        tag = Tag(namespace="artist", name="made up hand")
        session.add(tag)
        await session.flush()
        session.add(GalleryTag(gallery_id=api.ids[31], tag_id=tag.id))
        await session.merge(
            GalleryMetadata(gid=900, tags=[{"namespace": "language", "name": "chinese"}])
        )
    api.use("content")
    asked = []
    real = FavoritesRepository.tags_for_gallery_ids

    async def recording(self, gallery_ids):
        asked.append(sorted(gallery_ids))
        return await real(self, gallery_ids)

    monkeypatch.setattr(FavoritesRepository, "tags_for_gallery_ids", recording)

    def tags(body) -> dict[int, list[tuple[str, str]]]:
        items = [item for group in body["groups"] for item in group["items"]]
        assert all(tag["display"] for item in items for tag in item["tags"])
        return {
            item["gid"]: [(tag["namespace"], tag["name"]) for tag in item["tags"]]
            for item in items
        }

    contained = {31: [("artist", "made up hand")], 30: []}
    assert tags(await api.get(CROSS)) == contained
    # one query for the whole page
    assert asked == [sorted([api.ids[30], api.ids[31]])]

    favourites = await api.get(f"{FAVORITES}/status")
    assert tags(favourites) == contained | {40: [], 900: [("language", "chinese")]}

    asked.clear()
    second = await api.get(f"{FAVORITES}/status", page=2, page_size=1)
    assert set(tags(second)) == {40, 900}
    assert asked == [[api.ids[40]]]


async def test_content_groups_filter_search_and_page(api) -> None:
    await _mixed(api)

    review = await api.get(CROSS, tier="review")
    assert [group["kind"] for group in review["groups"]] == ["size_match", "title"]
    assert review["total_groups"] == 2
    # the totals per tier do not follow the filter
    assert review["counts"] == {"deletable": 2, "version": 1, "review": 2}

    second = await api.get(CROSS, tier="review", page=2, page_size=1)
    assert (second["count"], second["total_groups"], second["page"], second["page_size"]) == (
        1,
        2,
        2,
        1,
    )
    assert second["groups"][0]["kind"] == "title"

    found = await api.get(CROSS, q="lantern keeper")
    assert [group["kind"] for group in found["groups"]] == ["title"]
    assert found["total_groups"] == 1

    past = await api.get(CROSS, page=9, page_size=5)
    assert (past["groups"], past["total_groups"]) == ([], 5)

    for params in ({"page": 0}, {"page_size": 201}, {"tier": "other"}):
        assert (await api.http.get(CROSS, params=params)).status_code == 422


async def test_content_is_ready_after_one_finished_computation(api) -> None:
    await _mixed(api)
    assert (await api.get(CROSS))["ready"] is False

    async with api.factory() as session, session.begin():
        session.add(TaskRun(name="dedup-compute", run_id="made-up", status="success"))

    assert (await api.get(CROSS))["ready"] is True


async def test_refresh_under_the_content_engine_only_reads_the_list(api) -> None:
    await _mixed(api)
    marks = select(
        GalleryFingerprint.gallery_id,
        GalleryFingerprint.revision,
        GalleryFingerprint.links_revision,
    ).order_by(GalleryFingerprint.gallery_id)
    async with api.factory() as session:
        before = (await session.execute(marks)).all()
        signature = await DedupLinkRepository(session).cloud_signature()
    assert before and signature

    for worker in (True, False):
        api.use("content", worker=worker)
        body = await api.post(REFRESH, status=202)
        assert (body["engine"], body["stale"]) == ("content", False)
        assert body == await api.get(CROSS)

    async with api.factory() as session:
        assert (await session.execute(marks)).all() == before
        assert await DedupLinkRepository(session).cloud_signature() == signature


@pytest.mark.parametrize("action", ["dismiss", "restore"])
async def test_row_actions_are_refused_under_the_content_engine(api, action) -> None:
    api.use("content")

    result = await api.post(f"{CROSS}/1/{action}", status=409)

    assert result["detail"]["code"] == "engine_mismatch"


async def scan_marker(api) -> None:
    """Rows written by hand have no scan behind them."""
    async with api.factory() as session, session.begin():
        session.add(
            TaskRun(
                name="duplicates-cross-gid",
                run_id="made-up",
                status="success",
                completed_at=datetime.now(UTC),
            )
        )


async def test_title_engine_groups_can_be_paged(api) -> None:
    for key, members in (("one|a", [10, 11]), ("two|b", [20, 21])):
        await api.old_group(members, key=key, status="open")
    await scan_marker(api)

    body = await api.get(CROSS, page=2, page_size=1)

    assert (body["engine"], body["count"], body["total_groups"]) == ("title", 1, 2)
    assert (body["page"], body["page_size"], body["counts"], body["stale"]) == (2, 1, None, False)


@pytest.mark.parametrize(("engine", "expected"), [("title", None), ("content", {"keep": "a"})])
async def test_the_deletion_suggestion_shows_only_under_the_content_engine(
    api, monkeypatch, engine, expected
) -> None:
    class Stored:
        def __init__(self, session) -> None:
            pass

        async def list_duplicates(self):
            return [{"gid": 1, "copies": [], "suggestion": {"keep": "a"}}]

    api.use(engine)
    monkeypatch.setattr(duplicates, "GalleryRepository", Stored)

    body = await api.get("/api/scan/duplicates")

    assert body["groups"][0]["suggestion"] == expected


# -- resolving same-gid copies (spec §8.6, §13.4) --------------------------------

RESOLVE = "/api/scan/duplicates/7/resolve"
_REAL_SCAN_COPY = duplicates._scan_copy


def _cbz(path: Path, *pages: str) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for number, content in enumerate(pages):
            archive.writestr(f"{number:03}.jpg", f"made up page {content}")
    return path


@pytest.fixture
def copies(api, monkeypatch, tmp_path):
    """Serve ``paths`` as the copies of one gid; reports what was done with them."""
    done = {"ingested": [], "forgotten": []}
    paths: list[Path] = []

    class Repo:
        def __init__(self, session) -> None:
            pass

        async def list_duplicates(self):
            records = [
                {
                    "path": str(path),
                    "storage_type": path.suffix[1:] or "folder",
                    "page_count": 3,
                }
                for path in paths
            ]
            return [{"gid": 7, "copies": records}]

        async def delete_duplicate(self, gid) -> None:
            done["forgotten"].append(gid)

    class Ingest:
        def __init__(self, session) -> None:
            pass

        async def ingest(self, metas) -> None:
            done["ingested"] += metas

    async def scan_copy(path):
        return path

    monkeypatch.setattr(duplicates, "GalleryRepository", Repo)
    monkeypatch.setattr(duplicates, "GalleryIngestService", Ingest)
    monkeypatch.setattr(duplicates, "_scan_copy", scan_copy)
    monkeypatch.setattr(duplicates, "_scan_roots", lambda: [str(tmp_path)])
    api.use("content")
    done["paths"] = paths
    return done


def _request(path: Path, **more) -> dict:
    return {"path": str(path), "delete_others": True, **more}


async def test_resolve_deletes_copies_the_keeper_holds(api, copies, tmp_path) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a", "b", "c")
    smaller = _cbz(tmp_path / "smaller.cbz", "a", "b")
    copies["paths"] += [keep, smaller]

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == []
    assert body["groups"][0]["suggestion"] is None
    assert keep.exists() and not smaller.exists()
    assert (copies["ingested"], copies["forgotten"]) == ([keep], [7])


async def test_resolve_asks_before_deleting_pages_the_keeper_lacks(api, copies, tmp_path) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a", "b")
    other = _cbz(tmp_path / "other.cbz", "a", "x", "y")
    broken = tmp_path / "broken.cbz"
    broken.write_bytes(b"not an archive")
    copies["paths"] += [keep, other, broken]

    refused = await api.post(RESOLVE, _request(keep), status=409)

    assert refused["detail"]["code"] == "not_contained"
    # an unreadable copy lacks everything it says it has
    assert refused["detail"]["copies"] == [
        {"path": str(other), "missing_pages": 2},
        {"path": str(broken), "missing_pages": 3},
    ]
    assert other.exists() and broken.exists()
    assert (copies["ingested"], copies["forgotten"]) == ([], [])

    body = await api.post(RESOLVE, _request(keep, confirm_not_contained=True))

    assert body["failed_paths"] == []
    assert keep.exists() and not other.exists() and not broken.exists()


@pytest.mark.parametrize(
    ("name", "message"), [("keep.cbz", "The copy to keep cannot be read"), ("keep.rar", "格式不支持")]
)
async def test_resolve_never_deletes_behind_an_unreadable_keeper(
    api, copies, tmp_path, name, message
) -> None:
    keep = tmp_path / name
    keep.write_bytes(b"not an archive")
    other = _cbz(tmp_path / "other.cbz", "a")
    copies["paths"] += [keep, other]

    refused = await api.post(RESOLVE, _request(keep, confirm_not_contained=True), status=409)

    assert (refused["detail"]["code"], refused["detail"]["message"]) == (
        "keeper_unreadable",
        message,
    )
    assert other.exists()


def _folder(path: Path, *pages: str) -> Path:
    path.mkdir(parents=True)
    for number, content in enumerate(pages):
        (path / f"{number:03}.jpg").write_text(f"made up page {content}")
    return path


def _contents(path: Path) -> list[bytes]:
    """The pages of a copy; raises when one of them can no longer be read."""
    if path.is_dir():
        return [p.read_bytes() for p in sorted(path.iterdir()) if not p.is_dir()]
    with zipfile.ZipFile(path) as archive:
        return [archive.read(name) for name in archive.namelist()]


# Each returns (the copy to keep, a copy whose deletion would harm it or cannot be
# told apart from it).


def _symlinked_pages(root: Path) -> tuple[Path, Path]:
    other = _folder(root / "other", "a", "b")
    keep = root / "keep"
    keep.mkdir()
    for page in other.iterdir():
        (keep / page.name).symlink_to(page)
    return keep, other


def _symlinked_keeper(root: Path) -> tuple[Path, Path]:
    other = _cbz(root / "real.cbz", "a")
    keep = root / "keep.cbz"
    keep.symlink_to(other)
    return keep, other


def _symlinked_copy(root: Path) -> tuple[Path, Path]:
    keep = _cbz(root / "keep.cbz", "a")
    other = root / "link.cbz"
    other.symlink_to(keep)
    return keep, other


def _hard_link(root: Path) -> tuple[Path, Path]:
    keep = _cbz(root / "keep.cbz", "a")
    other = root / "again.cbz"
    os.link(keep, other)
    return keep, other


def _keeper_inside(root: Path) -> tuple[Path, Path]:
    other = _folder(root / "outer", "x")
    return _folder(other / "inner", "a"), other


def _copy_inside_keeper(root: Path) -> tuple[Path, Path]:
    keep = _folder(root / "outer", "a")
    return keep, _folder(keep / "inner", "b")


@pytest.mark.parametrize("engine", ["title", "content"])
@pytest.mark.parametrize(
    "shape",
    [
        _symlinked_pages,
        _symlinked_keeper,
        _symlinked_copy,
        _hard_link,
        _keeper_inside,
        _copy_inside_keeper,
    ],
)
async def test_resolve_never_deletes_what_the_keeper_depends_on(
    api, copies, tmp_path, engine, shape
) -> None:
    keep, other = shape(tmp_path)
    copies["paths"] += [keep, other]
    before = _contents(keep)
    api.use(engine)

    refused = await api.post(RESOLVE, _request(keep, confirm_not_contained=True), status=409)

    assert refused["detail"]["code"] == "same_file"
    assert refused["detail"]["copies"] == [{"path": str(other)}]
    assert _contents(keep) == before
    assert os.path.lexists(other)
    assert (copies["ingested"], copies["forgotten"]) == ([], [])


@pytest.mark.parametrize("engine", ["title", "content"])
@pytest.mark.parametrize("unreadable", ["keep.cbz", "other.cbz"])
async def test_resolve_deletes_nothing_it_cannot_look_at(
    api, copies, monkeypatch, tmp_path, engine, unreadable
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a")
    other = _cbz(tmp_path / "other.cbz", "a")
    copies["paths"] += [keep, other]
    api.use(engine)
    real = Path.lstat

    def denied(path):
        if path == tmp_path / unreadable:
            raise PermissionError(13, "made up", str(path))
        return real(path)

    monkeypatch.setattr(Path, "lstat", denied)

    refused = await api.post(RESOLVE, _request(keep), status=409)

    assert refused["detail"]["code"] == "same_file"
    monkeypatch.setattr(Path, "lstat", real)
    assert keep.exists() and other.exists()


async def test_resolve_under_title_still_deletes_copies_with_other_pages(
    api, copies, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a")
    other = _cbz(tmp_path / "other.cbz", "b")
    copies["paths"] += [keep, other]
    api.use("title")

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == []
    assert keep.exists() and not other.exists()


async def test_resolve_under_title_with_the_keeper_gone_deletes_nothing(
    api, copies, monkeypatch, tmp_path
) -> None:
    other = _cbz(tmp_path / "other.cbz", "a")
    copies["paths"] += [tmp_path / "gone.cbz", other]
    api.use("title")
    monkeypatch.setattr(duplicates, "_scan_copy", _REAL_SCAN_COPY)

    await api.post(RESOLVE, _request(tmp_path / "gone.cbz"), status=422)

    assert other.exists()


@pytest.mark.parametrize("engine", ["title", "content"])
async def test_resolve_waits_for_the_delete_lock_and_gives_up(
    api, copies, monkeypatch, tmp_path, engine
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a")
    other = _cbz(tmp_path / "other.cbz", "a")
    copies["paths"] += [keep, other]
    api.use(engine)
    monkeypatch.setattr(
        duplicates, "local_delete_lock", partial(local_delete_lock, timeout=0.3), raising=False
    )
    held, release = asyncio.Event(), asyncio.Event()

    async def another_deletion() -> None:
        async with local_delete_lock():
            held.set()
            await release.wait()

    holder = asyncio.create_task(another_deletion())
    await held.wait()
    try:
        # the application turns this into 409 ``delete_busy``
        with pytest.raises(LocalDeleteBusy):
            await api.post(RESOLVE, _request(keep))
    finally:
        release.set()
        await holder
    assert other.exists() and copies["ingested"] == []


async def test_resolve_stops_deleting_when_the_lock_is_lost(
    api, copies, monkeypatch, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a")
    other = _cbz(tmp_path / "other.cbz", "a")
    copies["paths"] += [keep, other]

    async def lost(self) -> None:
        raise LocalDeleteLockLost

    monkeypatch.setattr(DeleteLock, "ensure_held", lost)

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == [str(other)]
    assert other.exists() and copies["forgotten"] == []


def _after_review(monkeypatch, action) -> None:
    async def scan_then_act(path):
        action()
        return path

    monkeypatch.setattr(duplicates, "_scan_copy", scan_then_act)


async def test_resolve_keeps_a_copy_that_changed_after_it_was_compared(
    api, copies, monkeypatch, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a", "b", "c")
    other = _folder(tmp_path / "other", "a", "b")
    copies["paths"] += [keep, other]
    _after_review(monkeypatch, lambda: (other / "099.jpg").write_bytes(b"never compared"))

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == [str(other)]
    assert (other / "099.jpg").exists() and (other / "000.jpg").exists()
    assert copies["forgotten"] == []


async def test_resolve_counts_a_copy_already_gone_as_deleted(
    api, copies, monkeypatch, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a", "b", "c")
    other = _cbz(tmp_path / "other.cbz", "a", "b")
    copies["paths"] += [keep, other]
    _after_review(monkeypatch, other.unlink)

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == []
    assert keep.exists() and copies["forgotten"] == [7]


async def test_resolve_forgets_two_records_of_one_file(api, copies, tmp_path) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a", "b", "c")
    (tmp_path / "shelf").mkdir()
    other = _cbz(tmp_path / "shelf" / "other.cbz", "a", "b")
    (tmp_path / "alias").symlink_to(tmp_path / "shelf")
    copies["paths"] += [keep, other, tmp_path / "alias" / "other.cbz"]

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == []
    assert keep.exists() and not other.exists()
    assert copies["forgotten"] == [7]


async def test_resolve_counts_a_copy_removed_with_the_folder_around_it(
    api, copies, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a", "b", "c")
    outer = _folder(tmp_path / "outer", "a", "b")
    inner = _folder(outer / "inner", "a")
    copies["paths"] += [keep, outer, inner]

    body = await api.post(RESOLVE, _request(keep, confirm_not_contained=True))

    assert body["failed_paths"] == []
    assert keep.exists() and not outer.exists()
    assert copies["forgotten"] == [7]


async def test_resolve_reports_a_copy_it_can_no_longer_look_at(
    api, copies, monkeypatch, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a", "b")
    other = _cbz(tmp_path / "other.cbz", "a", "b")
    copies["paths"] += [keep, other]
    real = os.lstat

    def denied(path, *args, **kwargs):
        if os.fspath(path) == str(other):
            raise PermissionError(path)
        return real(path, *args, **kwargs)

    _after_review(monkeypatch, lambda: monkeypatch.setattr(os, "lstat", denied))

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == [str(other)]
    assert other.exists() and copies["forgotten"] == []


async def test_resolve_deletes_nothing_once_the_keeper_changed(
    api, copies, monkeypatch, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a", "b", "c")
    other = _cbz(tmp_path / "other.cbz", "a", "b")
    copies["paths"] += [keep, other]
    _after_review(monkeypatch, lambda: _cbz(keep, "z"))

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == [str(other)]
    assert other.exists()


async def test_resolve_compares_the_keeper_again_before_every_copy(
    api, copies, monkeypatch, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a")
    first = _cbz(tmp_path / "first.cbz", "a")
    second = _cbz(tmp_path / "second.cbz", "a")
    copies["paths"] += [keep, first, second]
    real = duplicates._delete_path

    def delete_then_lose_the_keeper(path):
        real(path)
        keep.unlink()

    monkeypatch.setattr(duplicates, "_delete_path", delete_then_lose_the_keeper)

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == [str(second)]
    assert not first.exists() and second.exists()


async def test_resolve_keeps_a_copy_that_changed_while_another_was_read(
    api, copies, monkeypatch, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a", "b", "c")
    second = _folder(tmp_path / "second", "a")
    third = _cbz(tmp_path / "third.cbz", "b")
    copies["paths"] += [keep, second, third]
    real = dedup_copies.read_copy

    def read_and_grow(path, storage_type, *, keeper):
        if path == third:
            (second / "099.jpg").write_bytes(b"never compared")
        return real(path, storage_type, keeper=keeper)

    monkeypatch.setattr(dedup_copies, "read_copy", read_and_grow)

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == [str(second)]
    assert (second / "099.jpg").exists() and not third.exists()


async def test_resolve_keeps_a_copy_that_appeared_after_the_comparison(
    api, copies, monkeypatch, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a")
    late = tmp_path / "late.cbz"
    copies["paths"] += [keep, late]
    _after_review(monkeypatch, lambda: _cbz(late, "only here"))

    body = await api.post(RESOLVE, _request(keep, confirm_not_contained=True))

    assert body["failed_paths"] == [str(late)]
    assert late.exists()


async def test_resolve_keeps_a_copy_whose_state_could_not_be_recorded(
    api, copies, monkeypatch, tmp_path
) -> None:
    keep = _cbz(tmp_path / "keep.cbz", "a")
    other = _cbz(tmp_path / "other.cbz", "a")
    copies["paths"] += [keep, other]
    real = dedup_copies._stamp

    def unreadable(path):
        if path == other:
            raise PermissionError(path)
        return real(path)

    monkeypatch.setattr(dedup_copies, "_stamp", unreadable)

    body = await api.post(RESOLVE, _request(keep, confirm_not_contained=True))

    assert body["failed_paths"] == [str(other)]
    assert other.exists()


async def test_resolve_is_not_stopped_by_the_sidecar_ingest_writes_into_the_keeper(
    api, copies, monkeypatch, tmp_path
) -> None:
    keep = _folder(tmp_path / "keep", "a", "b")
    (keep / ".galleryvault.json").write_bytes(b"{}")
    other = _cbz(tmp_path / "other.cbz", "a")
    copies["paths"] += [keep, other]

    def rewrite_sidecar() -> None:
        (keep / "new").write_bytes(b"{\"version\": 1}")
        (keep / "new").replace(keep / ".galleryvault.json")

    _after_review(monkeypatch, rewrite_sidecar)

    body = await api.post(RESOLVE, _request(keep))

    assert body["failed_paths"] == []
    assert not other.exists()


# -- engine status and check (spec §8.2) ----------------------------------------

ENGINE = "/api/library/duplicates/engine"
VERIFY = "/api/library/duplicates/verify"


async def test_the_engine_status_has_the_contract_shape(api, monkeypatch) -> None:
    await api.fill(books=versions(10, 11), clouds=())
    await api.settle()
    api.use("content", worker=False)

    body = await api.get(ENGINE)

    assert (body["engine"], body["worker_enabled"], body["ready"], body["imported"]) == (
        "content",
        False,
        False,
        True,
    )
    assert body["blockers"] == ["worker_disabled", "verify_missing"]
    assert body["progress"] == {
        "galleries": 2,
        "fingerprints": 2,
        "fingerprints_stale": 0,
        "links_stale": 0,
        "errors": 0,
        "errors_retrying": 0,
        "look_complete": 2,
        "running": False,
    }
    assert body["nomination"] == {
        "author_block_limit": AUTHOR_BLOCK_LIMIT,
        "skipped_galleries": 0,
        "skipped_authors": [],
    }
    assert body["verify"] == {
        "status": "none",
        "completed_at": None,
        "deletable_checked": 0,
        "deletable_failed": 0,
        "dismissed_groups": 0,
        "dismissed_pairs_missing": 0,
        "links": {"deletable": 0, "version": 0, "review": 0},
        "by_kind": {},
    }
    assert body["worker"] == {"alive": False, "failures": 0, "last_error": None, "retry_at": None}

    crashed = datetime(2030, 1, 2, tzinfo=UTC)
    monkeypatch.setattr(worker_state, "failures", 2)
    monkeypatch.setattr(worker_state, "last_error", "exit code 1")
    monkeypatch.setattr(worker_state, "retry_at", crashed)

    assert (await api.get(ENGINE))["worker"] == {
        "alive": False,
        "failures": 2,
        "last_error": "exit code 1",
        "retry_at": crashed.isoformat(),
    }


async def _checked(api) -> dict:
    """The ``verify`` object once the check started just now has ended."""
    async with asyncio.timeout(20):
        while (found := (await api.get(ENGINE))["verify"])["status"] == "running":
            await asyncio.sleep(0.05)
    return found


async def test_a_started_check_runs_and_reports(api) -> None:
    await api.fill(books=versions(10, 11), clouds=())
    await api.settle()
    api.use("content")

    assert await api.post(VERIFY, status=202) == {"started": True}

    found = await _checked(api)
    assert (found["status"], found["deletable_checked"], found["links"]["version"]) == (
        "passed",
        0,
        1,
    )
    assert "verify_missing" not in (await api.get(ENGINE))["blockers"]


async def test_a_check_fails_when_a_deletable_pair_cannot_be_read(api) -> None:
    # the made-up galleries have no files behind them
    await api.fill(books=(Book(10, pages("a", 12)), Book(11, pages("a", 12))), clouds=())
    await api.settle()
    api.use("content")

    await api.post(VERIFY, status=202)

    found = await _checked(api)
    assert (found["status"], found["deletable_checked"], found["deletable_failed"]) == (
        "failed",
        1,
        1,
    )
    assert "verify_failed" in (await api.get(ENGINE))["blockers"]


async def test_a_check_that_cannot_start_says_why(api) -> None:
    await api.fill(books=versions(10, 11), clouds=())
    api.use("content", worker=False)
    assert (await api.post(VERIFY, status=409))["detail"]["code"] == "worker_disabled"

    api.use("content")
    assert (await api.post(VERIFY, status=409))["detail"]["code"] == "links_stale"

    await api.settle()
    async with api.factory() as session, session.begin():
        session.add(TaskRun(name="dedup-verify", run_id="made-up", status="running"))
    assert (await api.post(VERIFY, status=409))["detail"]["code"] == "task_running"
